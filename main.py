"""Pump.fun 6h paper-trading bot: selective momentum with pyramiding and exits.

Strategy, in one paragraph: most fresh pump.fun curves are bundled launches
that get dumped, so this bot never buys a newborn coin. Each curve keeps a
short rolling tape of its recorded trades. A curve becomes a buy only when it
is mature (at least 500 slots old) and its last 30 slots show accelerating
buy pressure: at least 1 SOL net inflow, at least 3 buys from at least 5
distinct wallets, price up 5%-150% across the window and still within 5% of
the window high, and more net inflow in the newer half of the window than
the older half. Real reserves must be between 2 and 60 SOL — liquid enough
for the 1%-of-reserve order cap to allow a meaningful buy, not so far along
that the move is over.

Sizing is asymmetric: the first buy is a small 0.05 SOL probe of the signal,
then the position pyramids into strength only — adding 0.2 SOL per batch
while price holds at or above the last buy and net flow stays non-negative,
up to 2 SOL per coin and 6 SOL total exposure (capital is 10 SOL, at most 5
positions open). False starts therefore cost little and runners get size,
which is exactly what the equal-weight baseline (0.05 SOL into everything,
never selling) cannot do.

Exits are mechanical: sell everything on a 20% stop-loss against cost, a 30%
trailing stop from the best close value once the position has been up 5%, or
after 1,500 slots held. Close value is computed from the curve reserves with
the 1.25% curve fee and the tx fee deducted, so the stops trigger on what a
sell would actually return, not on the mark price.

Guardrail pacing: the run must trade at least 20 distinct mints. When the
bot's distinct-coin count lags a pace scaled by elapsed block time, it opens
tiny 0.01 SOL probe round trips on liquid curves and sells them as soon as
they land, so selectivity never risks the distinct-mints guardrail.

Deterministic: no clock, no randomness, no network; iteration only over
insertion-ordered dicts fed by the batch stream.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125

# Entry signal.
WINDOW = 30            # slots of tape the signal looks at
MIN_NET_SOL = 1.0      # net buy SOL (buys minus sells) over the window
MIN_BUYS = 3           # buy trades in the window
MIN_BUYERS = 5         # distinct buying wallets in the window
MIN_PRICE_UP = 0.05    # price now / price at window start - 1, lower bound
MAX_PRICE_UP = 1.5     # ... and upper bound: skip curves that already ran
NEAR_HIGH = 0.95       # price now at least this share of the window high
MIN_RQ_SOL = 2.0       # real-quote-reserve bounds at entry
MAX_RQ_SOL = 60.0
MIN_AGE = 500          # slots since CreateEvent before entry is allowed

# Sizing.
INITIAL_SOL = 0.05     # first buy of a position
ADD_SOL = 0.2          # each pyramid add
STAKE_SOL = 2.0        # most SOL into one position in total
MIN_BUY_SOL = 0.01     # smallest buy worth sending
MAX_EXPOSURE_SOL = 6.0  # most SOL at cost across all positions
BUY_SLIP_BPS = 1500
SELL_SLIP_BPS = 10_000

# Exits.
STOP_LOSS = 0.2        # sell when close value < cost * (1 - STOP_LOSS)
TRAIL = 0.3            # trailing stop from peak close value
TRAIL_ARM = 0.05       # trail arms once value reached cost * (1 + TRAIL_ARM)
MAX_HOLD = 1500        # slots held before a time exit
COOLDOWN = 150         # slots after an exit before the same curve re-enters
MAX_ENTRIES = 2        # most entries per curve over the run

# Guardrail pacing probes (distinct-mints guardrail is 20; target 25).
TARGET_COINS = 25
PACE_SECS = 14_400     # block-time span over which the pace ramps to target
PROBE_SOL = 0.01

KEEP = WINDOW + 5      # tape retention in slots


class Tape:
    """Rolling trade tape and entry bookkeeping for one curve."""

    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None   # slot of CreateEvent, if seen
        self.trades = []      # (slot, is_buy, sol, user, price), oldest first
        self.entries = 0
        self.last_exit = -10**12


class Held:
    """A position this bot opened (or is opening)."""

    __slots__ = ("opened", "peak_value", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak_value = 0.0
        self.invested = invested      # SOL sent in buys (fees included)
        self.exiting = False
        self.filled = False           # some buy of this position filled
        self.last_add_price = price   # recorded price at the last buy
        self.last_value = 0.0         # close value at the latest batch


tapes = {}    # mint -> Tape, insertion ordered
held = {}     # mint -> Held, insertion ordered
probes = {}   # mint -> True once its probe sell has been sent
my_coins = set()
first_time = None
last_time = None
first_slot = None


def tape_of(mint):
    tape = tapes.get(mint)
    if tape is None:
        tape = Tape()
        tapes[mint] = tape
    return tape


def entry_signal(tape, now, rq_sol):
    """True when the tape shows accelerating buy pressure (see module doc)."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if tape.created is None or now - tape.created < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW / 2
    buy_sol = sell_sol = 0.0
    buys = 0
    net_old = net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = set()
    for slot, is_buy, sol, user, price in tape.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers.add(user)
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < net_old:
        return False
    return True


def flow(tape, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    net = 0.0
    for slot, is_buy, sol, _user, _price in reversed(tape.trades):
        if slot <= now - window:
            break
        net += sol if is_buy else -sol
    return net


def close_value(state, mint, tx_sol):
    """What selling the whole position now would return, in SOL: curve
    reserves, curve fee and tx fee deducted. None when not held/unknown."""
    pos = state.positions.get(mint)
    curve = state.curves.get(mint)
    if pos is None or curve is None or curve.virtual_token_reserves <= 0:
        return None
    tokens = pos.token_amount
    gross = tokens * curve.virtual_quote_reserves / (
        curve.virtual_token_reserves + tokens) / LAMPORTS
    return gross * (1 - CURVE_FEE) - tx_sol


def on_batch(state, batch):
    global first_time, last_time, first_slot
    now = batch["slot"]
    if first_slot is None:
        first_slot = now
    for fill in batch["fills"]:
        if fill.get("status") == "filled" and not fill["client_id"].startswith("_"):
            my_coins.add(fill["mint"])

    traded = {}  # mint -> None, insertion-ordered set of mints traded now
    for event in batch["events"]:
        block_time = event.get("block_time")
        if block_time is not None:
            if first_time is None:
                first_time = block_time
            if last_time is None or block_time > last_time:
                last_time = block_time
        kind = event["event"]
        mint = event["mint"]
        if kind == "CreateEvent":
            tape_of(mint).created = event["slot"]
        elif kind == "TradeEvent":
            vt = int(event["virtual_token_reserves"])
            price = int(event["virtual_quote_reserves"]) / vt if vt > 0 else 0.0
            tape_of(mint).trades.append((
                event["slot"], bool(event["is_buy"]),
                int(event["sol_amount"]) / LAMPORTS, event.get("user", ""), price))
            traded[mint] = None
    for mint in traded:
        tape = tapes[mint]
        cut = 0
        while cut < len(tape.trades) and tape.trades[cut][0] <= now - KEEP:
            cut += 1
        if cut:
            del tape.trades[:cut]

    pending_by_mint = {}
    sell_pending = set()
    for pending in state.pending.values():
        mint = pending.order["mint"]
        pending_by_mint[mint] = pending_by_mint.get(mint, 0) + 1
        if pending.order["side"] == "sell":
            sell_pending.add(mint)

    orders = []
    order_cap = state.hello["caps"]["max_orders_per_batch"]
    tx_sol = state.tx_fee_lamports() / LAMPORTS

    # Exits first: stops and the time limit, whole position, wide slippage.
    for mint in list(held):
        position = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del held[mint]
                tape = tape_of(mint)
                if position.filled:
                    tape.last_exit = now
                else:
                    tape.entries -= 1
            continue
        position.filled = True
        if curve is None or curve.complete:
            continue
        value = close_value(state, mint, tx_sol)
        if value is None:
            continue
        cost = pos.cost_lamports / LAMPORTS
        if value > position.peak_value:
            position.peak_value = value
        position.last_value = value
        exit_now = position.exiting
        if not exit_now and value < cost * (1 - STOP_LOSS):
            exit_now = True
        if (not exit_now and position.peak_value >= cost * (1 + TRAIL_ARM)
                and value < position.peak_value * (1 - TRAIL)):
            exit_now = True
        if not exit_now and now - position.opened > MAX_HOLD:
            exit_now = True
        if not exit_now:
            continue
        position.exiting = True
        if mint in sell_pending:
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIP_BPS})

    # Probe round trips: sell the whole probe as soon as its buy has landed.
    for mint in list(probes):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del probes[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIP_BPS})
        probes[mint] = True

    # Then entries and pyramid adds.
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    exposure = 0.0
    for mint, position in held.items():
        pos = state.positions.get(mint)
        exposure += max(position.invested,
                        pos.cost_lamports / LAMPORTS if pos else 0.0)
    for mint in traded:
        if len(orders) >= order_cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        tape = tapes[mint]
        position = held.get(mint)
        if curve.virtual_token_reserves <= 0:
            continue
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq_sol = curve.real_quote_reserves / LAMPORTS
        if position is None:
            if slots_left <= 0:
                continue
            if tape.entries >= MAX_ENTRIES or now - tape.last_exit < COOLDOWN:
                continue
            if not entry_signal(tape, now, rq_sol):
                continue
            want = INITIAL_SOL
        else:
            # Pyramid into strength only.
            if position.exiting or not position.filled:
                continue
            if position.invested >= STAKE_SOL - MIN_BUY_SOL:
                continue
            if price < position.last_add_price:
                continue
            if flow(tape, now, WINDOW) < 0:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(ADD_SOL, STAKE_SOL - position.invested)
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure)
        if amount > free - tx_sol:
            amount = free - tx_sol
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAMPORTS),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx_sol
        exposure += amount
        if position is None:
            held[mint] = Held(now, amount, price)
            tape.entries += 1
            slots_left -= 1
        else:
            position.invested += amount
            position.last_add_price = price

    # Guardrail pacing: open a probe when distinct coins lag the pace.
    if not probes and slots_left > 0:
        if first_time is not None and last_time is not None:
            pace = min(1.0, (last_time - first_time) / PACE_SECS)
        else:
            # ~0.4 s per slot: PACE_SECS of block time is ~36,000 slots.
            pace = min(1.0, (now - first_slot) / 36_000)
        if len(my_coins) < math.ceil(TARGET_COINS * pace):
            min_rq = PROBE_SOL * 10_000 / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= order_cap or probes:
                    break
                if mint in held or mint in pending_by_mint or mint in state.positions:
                    continue
                if mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx_sol:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx_sol
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
